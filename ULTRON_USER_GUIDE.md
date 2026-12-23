# ULTRON User Guide

## Text mode

Enter a request in the message box. ULTRON may answer directly, open an app or website, or plan and execute desktop tools.

## Voice mode

ULTRON loads Faster-Whisper in the background. When voice mode becomes available, the voice interface listens and speaks replies. Use `Stop Speaking` to stop text-to-speech output and `Switch to Text Mode` to return to chat.

## Task history

Use `Task history` in the sidebar to:

- Refresh workflow history
- Inspect workflow plans and step results
- Cancel a selected workflow
- Resume a paused, cancelled or failed workflow
- Retry failed steps

## Safe actions

ULTRON asks for confirmation for high-impact tools such as deletion, overwrite, process termination, power actions and browser upload/download operations. Failed tools are reported as failed and successful operations are not repeated unnecessarily.

## OCR

OCR is available only when both `pytesseract` and the Tesseract executable are installed and discoverable.

## Browser automation

Playwright actions are available only when Playwright and Chromium are installed. Sensitive forms and purchases require user authorization and are not submitted automatically.
Search requests try multiple providers. If providers return anti-bot pages or network errors, ULTRON reports the failure without presenting invented results.
