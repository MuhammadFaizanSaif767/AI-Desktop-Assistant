# ULTRON 1.0.0 Beta Test Report

## Development-machine results

Passed:

- 39 automated regression tests passed.
- External `%LOCALAPPDATA%\ULTRON AI` settings and workflow databases were created and read back without deleting existing data.
- The portable executable remained running for a 15-second smoke check.
- Portable executable startup passed.
- Portable release size: approximately 1077 MB.
- Portable release contains `ULTRON.exe`, `_internal`, documentation and requirements.
- No hardcoded development source path was found in text release assets.
- Ollama runtime check passed with `qwen2.5:7b-instruct-q4_K_M`.
- Microphone recording and Faster-Whisper initialization passed.
- Faster-Whisper transcribed generated speech as `Open Notepad`.
- pyttsx3 engine initialization passed.
- Windows built-in OCR extracted text from a real screenshot.
- Playwright Chromium launched and loaded pages.
- Local Playwright upload/download and text extraction passed.
- Real Calculator open/close and Notepad text/save workflows passed.
- DOCX, PDF, XLSX, PPTX, TXT, HTML and source outputs passed automated file reopen checks.
- Settings persistence passed with a temporary SQLite database.
- Workflow persistence, cancellation and retry state passed unit tests.
- Source startup measured approximately 416 MB working set.

Blocked or pending:

- Inno Setup was unavailable; no installer binary or signature was produced.
- No clean Windows 11 PC or VM was available.
- Full spoken conversational acceptance was not performed.
- Google and DuckDuckGo external searches were blocked or returned incomplete pages.
- Live TTS interruption and recovery listening were not performed.
- Installer uninstall/reinstall persistence was not executed.

## External acceptance status

No external beta acceptance is claimed. The next beta tester should use `ULTRON_BETA_TEST_CHECKLIST.md` on a separate Windows 11 machine and record results here.

## Search-provider observations

- Google: anti-bot challenge during automated browser test.
- DuckDuckGo: network/page error or incomplete result page.
- Brave: no usable result page in the current automated network run.
- The application reports failures and never invents search results.

## Release recommendation

ULTRON is suitable for internal beta testing. It is not suitable to be described as clean-machine certified or publicly signed until the pending external and installer checks are completed.
