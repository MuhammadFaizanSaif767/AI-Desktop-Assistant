# ULTRON AI

ULTRON is a local Windows desktop AI assistant built with PySide6, Ollama, Faster-Whisper and pyttsx3. It supports text chat, voice mode, desktop application control, file and document operations, a local SQLite workflow engine, OCR hooks and an optional Playwright browser engine.

## Run

1. Install Python 3.12.
2. Install Ollama and the configured model:
   `ollama pull qwen2.5:7b-instruct-q4_K_M`
3. Run `ULTRON_setup.bat`.
4. Run `UITRON.bat`.

The application uses no paid or cloud AI service.

## Tests

Run `run_tests.bat` or:

`py -3.12 -m unittest discover -s tests -p "test_*.py" -v`

## Optional local integrations

- OCR: install `pytesseract` and the Tesseract OCR executable. Set `ULTRON_TESSERACT_PATH` if Tesseract is not on `PATH`.
- Browser automation: install Playwright and its Chromium browser:
  `py -3.12 -m pip install playwright`
  `py -3.12 -m playwright install chromium`

ULTRON reports missing OCR or browser dependencies explicitly and does not claim that these features are available when they are not.

## First-run setup

ULTRON checks Ollama, the configured model, microphone availability, Playwright/Chromium and OCR support after startup. Missing dependencies are shown with recovery instructions. ULTRON does not download or require paid services automatically.

## Distribution

- Portable: use `release\ULTRON-1.0.0-portable` or `dist\ULTRON`.
- Installer source: compile `ULTRON.iss` with Inno Setup.
- No installer binary or digital signature is included by default.
