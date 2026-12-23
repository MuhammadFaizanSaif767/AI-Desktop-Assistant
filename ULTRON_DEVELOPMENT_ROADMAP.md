# ULTRON AI Development Roadmap

## Core agent phase status

- Phase 2 core agent implementation is in progress.
- Completed in this phase: structured task-intake output parsing, tool argument schema validation, text-JSON tool-call fallback, invalid-call dispatch prevention, cancellation-preserving execution logs, and explicit recovery/verification guidance.
- Backup: `backups/main.py.pre-core-agent-20261220.py`
- Focused tests: `tests/test_agent_core.py`

## Intelligent tool planning and workflow phase status

- Phase 2/3 implementation is in progress.
- Added capability metadata for all 38 registered tools.
- Added local-LLM capability-based tool selection with registered-name enforcement and keyword fallback.
- Added SQLite workflow storage with plan steps, dynamic tool steps, pending/running/completed/failed/cancelled/paused states, retry, cancellation, and incomplete-workflow recovery.
- Added task context variables and continuation/new-task separation.
- Added duplicate-success prevention and bounded repeated-failure blocking.
- Backup: `backups/main.py.pre-workflow-phase-20261220.py`
- Tests: `tests/test_workflow_architecture.py`

## Phase 3 Windows and workflow integration status

- Added a dependency-aware scheduler with cycle detection, ready-step scheduling, blocked dependencies, configurable retry limits, and SQLite-persisted state.
- Added a PySide6 task-history page with refresh, step detail, cancellation, resume, and failed-step retry controls.
- Expanded registered tools with mouse actions, active-window detection, UI Automation visible-text reading, local OCR hooks, and browser navigation/tab/scroll actions.
- Added window move/resize support and configurable screenshot locations.
- Phase 3 tests increased to 25 passing tests.
- Real-Windows smoke checks confirmed Calculator opening/window detection/closing and in-project Notepad file creation/opening/closing.
- Remaining real-device limitations: Tesseract OCR and browser automation packages/executables are not installed, sensitive browser upload/download workflows are not claimed complete, and live OCR acceptance was not possible in this environment.

## Phase 4 voice, browser, OCR and reliability status

- Added `vision/ocr.py` with package/executable detection and configurable `ULTRON_TESSERACT_PATH`.
- Integrated screenshot OCR through a clear success/failure result path.
- Added `browser/engine.py` with optional Playwright/Chromium lifecycle, navigation, search, text extraction, tabs, scrolling, text interaction, fill, download and authorized upload methods.
- Existing browser tools remain usable only as safe keyboard fallback when Playwright is unavailable.
- Added microphone input-device initialization checks.
- Added interruptible pyttsx3 speech with an explicit stop-speech control.
- Added real document writer tests for TXT, DOCX, PDF, XLSX, PPTX, HTML, Python and C++ output.
- Added setup, architecture, user and test-report documentation.
- Current test count: 34 passing tests.
- Unresolved environment requirements: Tesseract executable, pytesseract package, Playwright package and Chromium binaries.

## Phase 5 finalization status

- Created a project-local `.venv`.
- Added project-local Playwright Chromium under `.browsers`.
- Added Windows built-in OCR fallback and real screenshot OCR.
- Added persistent settings and a Settings page.
- Added final setup, release and test documentation.
- Added PyInstaller release build support.
- Verified 35 tests.
- Verified packaged executable startup.
- Remaining work: signed installer, icon/version metadata, clean-machine testing and live conversational voice testing.

## Guiding constraints

- Preserve the existing PySide6 interface and local Ollama workflow.
- Keep `qwen2.5:7b-instruct-q4_K_M` as the configured model until testing proves a replacement is necessary.
- Preserve working features.
- Make incremental, reversible changes.
- Keep all source and test changes inside this project folder.
- Add no cloud AI or paid service dependency.
- Do not perform destructive tests on personal files.

## Phase 0: stabilization and test infrastructure

### Objectives

- Prevent further refactoring from breaking the current application.
- Create the smallest safe test base before structural changes.

### Deliverables

- `tests/` package
- Unit tests for path validation and filename safety
- Unit tests for document JSON/CSV validation
- Unit tests for tool argument parsing
- Ollama and dependency availability smoke checks
- AST/source checks that do not launch the GUI or automation
- Temporary-directory test helpers

### Exit criteria

- Test commands run through one documented runner.
- Existing file, tool and parser behavior has measurable baseline coverage.

## Phase 1: configuration and project structure

### Objectives

- Separate configuration and cross-cutting concerns from `main.py`.
- Preserve behavior through gradual extraction.

### Proposed modules

- `config/settings.py`
- `security/permissions.py`
- `security/paths.py`
- `agent/planning.py`
- `agent/execution.py`
- `tools/registry.py`
- `automation/windows.py`
- `automation/browser.py`
- `documents/files.py`
- `documents/templates.py`
- `memory/session_store.py`
- `voice/whisper.py`
- `voice/speech.py`
- `ui/main_window.py`
- `tests/`

### Exit criteria

- A configuration module owns Ollama, model, voice and UI constants.
- Path and confirmation policies are reusable.
- `main.py` becomes an entry point as modules mature.

## Phase 2: core agent and tool architecture

### Objectives

- Make LLM planning reliable and predictable.
- Reduce fixed regex routing.
- Add context-aware clarification and result verification.

### Work items

1. Replace scattered tool dispatch with a typed registry.
2. Validate tool names and arguments before execution.
3. Add structured task intents and planner output.
4. Separate clarification, planning, execution and verification stages.
5. Preserve current fast paths only for safe, fully verifiable commands.
6. Add one explicit recovery decision after tool failures.
7. Improve follow-up context isolation.
8. Ensure failed tools never appear as successful operations.

### Safety gates

- Tool permission classes
- Path validation
- Confirmation policy
- Execution timeout
- Cancellation
- Result verification

### Exit criteria

- The agent handles multi-tool requests in the correct order.
- It asks only for genuinely missing essential details.
- It reports exact successes, failures and incomplete work.

## Phase 3: workflow engine

### Objectives

- Execute recoverable workflows instead of isolated tool calls.

### Work items

- JSON/typed workflow plan
- Ordered steps and dependencies
- Status values: pending, running, succeeded, failed, cancelled, skipped
- Retry policy
- Step-level progress
- Cancellation from the GUI
- Verification callback
- Persisted task state
- Human-readable plan display
- Resume only explicitly requested and only for recoverable steps

### Exit criteria

- A multi-step task can be cancelled and reported accurately.
- A recoverable failure can retry or stop without retrying unrelated completed steps.
- Completed steps are not falsely executed again after a follow-up clarification.

## Phase 4: Windows automation

### Objectives

- Improve application and window control using reliable Windows mechanisms.

### Work items

- Unified application registry and launch/focus/close operations
- Process title and executable detection
- Window resize, move, restore and activate operations
- More complete keyboard shortcuts
- Mouse click, right-click, double-click and drag primitives
- UI Automation control lookup with better error messages
- Optional OCR for visible text
- Screenshot metadata and named output support
- Screen-reading tool that distinguishes capture from OCR interpretation

### Browser work items

- Add an offline browser automation option only if a suitable dependency is already available or is needed.
- Add navigation, tab switching, visible-text reading and controlled clicking.
- Do not support purchases or sensitive form submission without explicit authorization.

### Exit criteria

- Safe operations are verified against window/process state where possible.
- Coordinate actions are used only for UI elements that cannot be reached through UI Automation.
- Browser actions are limited and explicitly confirmed when sensitive or irreversible.

## Phase 5: file and document management

### Objectives

- Turn existing file operations into a reusable, loss-aware subsystem.

### Work items

- Consolidate path, backup and overwrite policy
- Test text, code, JSON, CSV, DOCX, PDF, XLSX and PPTX operations
- Improve DOCX formatting: title, headings, headers, footers and page numbers
- Improve PDF layout and basic metadata
- Improve XLSX worksheet, formulas, chart and formatting support
- Improve PPTX titles, slide layouts and charts
- Preserve Office formatting during editing where supported
- Add recent-file metadata search
- Add duplicate-file detection
- Add extension filtering and file organization workflows
- Add backup restoration

### Exit criteria

- All supported formats have safe create/read/edit verification tests.
- Existing office formatting limitations are documented rather than hidden.

## Phase 6: memory and task history

### Objectives

- Add useful local memory without storing sensitive data unnecessarily.

### Work items

- SQLite session database
- Session identifiers
- Conversation turn storage
- Task plans and step results
- Start, update and completion timestamps
- Error records
- Redaction for paths and sensitive text only where needed
- Clear history control
- Session list/resume controls
- Separate unrelated task contexts

### Security

- No passwords or authentication tokens in memory
- No clipboard content persistence unless explicitly requested
- Local database error handling
- Optional retention policy

### Exit criteria

- Users can resume a session or start a clean task.
- Task history demonstrates actual execution, not imagined success.

## Phase 7: voice and UI

### Objectives

- Improve voice robustness and make execution state clear.

### Work items

- Lazy Whisper loading with memory diagnostics
- Microphone availability and permission checks
- Stop/cancel speech control
- Better recording status and timeout handling
- Recognition fallback/error messaging
- Reusable voice worker lifecycle
- Message bubbles for user, assistant, plan, tool, success, warning and error
- Loading and progress UI
- Settings page
- Session history page
- Responsive disable/enable state cleanup

### Exit criteria

- Voice mode handles model, microphone and speech failures gracefully.
- Worker shutdown does not block or crash the GUI.
- UI remains responsive during Ollama, Whisper and document tasks.

## Phase 8: testing and optimization

### Objectives

- Demonstrate core features and document non-testable limitations.

### Test groups

1. AI connectivity and model availability
2. Planner and clarification behavior
3. Tool arguments and registry dispatch
4. Application opening and switching
5. Keyboard, mouse and window automation
6. Screenshots and OCR
7. Browser navigation
8. File CRUD and organization
9. Safe deletion
10. Document formats
11. Multi-step workflows
12. Cancellation and retries
13. Voice input/output
14. GUI responsiveness
15. Session history

### Optimization

- Profile startup and model loading
- Keep one loaded Ollama model and one Whisper model
- Remove or lazy-load unused UI dependencies
- Use bounded searches
- Use thread-safe worker cleanup
- Pin tested dependency versions without unnecessarily increasing install size

## Phase 9: setup, documentation and distribution

### Objectives

- Make the application reliable and easy to run.

### Deliverables

- Updated `ULTRON_requirements.txt` or lock file
- Virtual environment setup guidance
- Ollama installation check
- Model availability and pull instructions
- Microphone and permission checks
- `README.md`
- Troubleshooting guide
- Startup script improvements
- Optional packaging instructions
- Dependency-free source smoke check

### Packaging rule

- Investigate a PyInstaller or alternative executable build only after core tests pass.
- Do not bundle Ollama or the Whisper model.
- Keep the normal Python setup usable.

## Implementation sequence

1. Stabilization tests
2. Configuration and typed registry
3. Core agent
4. Workflow engine
5. Memory and permissions
6. Windows automation
7. File/document completion
8. Voice/UI polish
9. Full testing and setup/docs

This sequence keeps existing chat, file, document and voice behavior available while the implementation is being modularized.

## Initial implementation recommendation

Before broad feature expansion, implement:

1. Safe test infrastructure
2. A typed tool registry with argument validation
3. Unified confirmation and path policy
4. SQLite task/session storage
5. Workflow state and verification

These five foundations will reduce risk in later automation and UI work.

## Final validation status

- 35 automated tests pass.
- Ollama local chat tested successfully.
- Real microphone recording, Faster-Whisper transcription and pyttsx3 initialization tested.
- Windows OCR and Playwright browser automation tested.
- Real Notepad project-file typing and saving tested.
- Packaged executable startup and 1077 MB core package size verified.
- Inno Setup compiler and clean Windows VM remain unavailable.
- Complete conversational voice interruption and clean-machine installer acceptance remain pending.
