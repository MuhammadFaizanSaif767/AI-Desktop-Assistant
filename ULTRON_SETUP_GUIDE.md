# ULTRON Setup Guide

## Requirements

- Windows 11
- Python 3.12
- Ollama
- The `qwen2.5:7b-instruct-q4_K_M` model
- A microphone for voice input

## Dependency installation

Run `ULTRON_setup.bat`. It verifies Python 3.12 and imports the declared dependencies.

## Ollama

Install Ollama separately, start its service, and verify:

`ollama list`

Install the configured model:

`ollama pull qwen2.5:7b-instruct-q4_K_M`

The application continues to use the existing local model configuration.

At startup ULTRON reports whether Ollama is running and whether the configured model exists.

## OCR

OCR is optional.

1. Install Python support:
   `py -3.12 -m pip install pytesseract`
2. Install the Tesseract OCR executable.
3. Add Tesseract to `PATH`, or set:
   `setx ULTRON_TESSERACT_PATH "C:\Program Files\Tesseract-OCR\tesseract.exe"`
4. Restart ULTRON.

The screen OCR tool reports missing package or executable components clearly.
Windows 11 built-in OCR projections are included as a fallback in the project environment.

## Playwright browser automation

1. Install the package:
   `py -3.12 -m pip install playwright`
2. Install Chromium:
   `py -3.12 -m playwright install chromium`
3. Restart ULTRON.
Project setup installs Chromium under the project `.browsers` directory.

Browser upload and download actions require confirmation. The engine does not submit sensitive forms or make purchases automatically.

## Troubleshooting

- `Cannot connect to Ollama`: start Ollama and verify the model.
- `No usable microphone`: check Windows sound/input permissions and default recording device.
- OCR unavailable: verify both the Python package and Tesseract executable.
- Playwright unavailable: verify both the Python package and installed Chromium browser.
- Search failed: check network access and retry. ULTRON tries Bing, DuckDuckGo and Brave and reports anti-bot or empty pages instead of inventing results.
