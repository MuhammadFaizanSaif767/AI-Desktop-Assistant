# ULTRON Architecture

## Main application

`main.py` remains the PySide6 entry point and compatibility layer. It contains the chat UI, worker threads, Windows tools, document writers and existing command routing.

## Agent modules

- `agent/planner.py`: structured task-intake parsing
- `agent/tool_registry.py`: capability metadata and registered tool discovery
- `agent/context.py`: new-task/continuation context variables
- `agent/workflow.py`: SQLite workflows and steps
- `agent/scheduler.py`: dependency-aware step scheduling, retries and cycle detection

## Execution flow

1. User input
2. Task-intake clarification
3. Capability-based tool selection
4. Structured tool-call validation
5. Dependency-aware workflow recording
6. Tool execution and verification
7. Failure recovery or cancellation
8. Final truthful response

## Optional integrations

- `vision/ocr.py`: detects pytesseract and Tesseract, then extracts text from screenshots
- `browser/engine.py`: optional local Playwright Chromium engine

## Persistence

Workflows are stored in `memory/ultron_workflows.sqlite3` inside the project. The schema stores workflow status, plan steps, dynamic tool steps, dependencies, retry limits, results and errors.

## Safety

Tool calls are validated against registered schemas. Unknown tools are rejected. High-impact operations use confirmations. File operations use approved folders or base-name path validation. Shell commands use blocked-pattern checks and confirmation.
