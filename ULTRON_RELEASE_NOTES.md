# ULTRON 1.0.0 Release Notes

## Distribution

- Portable: copy the `ULTRON-1.0.0-portable` folder and run `ULTRON.exe`.
- Installer: compile `ULTRON.iss` with Inno Setup.

## Requirements

- Windows 11
- Ollama running locally
- `qwen2.5:7b-instruct-q4_K_M`
- Microphone and Windows audio permissions for voice mode
- Tesseract or Windows built-in OCR support
- Playwright Chromium for advanced browser automation

## Known limitations

- No installer binary is included until Inno Setup is compiled.
- No clean Windows 11 or separate-PC acceptance test is included.
- Full live conversational interruption testing is not completed.
- Google and DuckDuckGo can block automated searches.
- Live TTS listening quality requires a real spoken acceptance test.
- Bing, DuckDuckGo and Brave can reject automated traffic or return anti-bot pages.
