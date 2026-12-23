# ULTRON 1.0.0 Beta Test Checklist

## Development-machine smoke test

- [ ] Start `release/ULTRON-1.0.0-portable/ULTRON.exe`.
- [ ] Verify Ollama status appears when Ollama is running.
- [ ] Verify missing-model instructions appear if the model is absent.
- [ ] Verify missing-microphone instructions appear if no input device exists.
- [ ] Verify OCR status is reported.
- [ ] Verify Playwright/Chromium status is reported.
- [ ] Open Calculator and close it.
- [ ] Open Notepad, type text, save in a dedicated test folder and reopen it.
- [ ] Create TXT, DOCX and PDF files in a dedicated test folder.
- [ ] Read and reopen the generated documents.
- [ ] Take a screenshot and verify OCR text extraction.
- [ ] Open a browser and navigate to a known local HTML file.
- [ ] Test a real search and record the provider, anti-bot response or search result.
- [ ] Test Playwright local upload and permitted download.
- [ ] Cancel a running workflow and verify its cancelled state.
- [ ] Resume or retry a failed workflow step.
- [ ] Save settings and reopen the application.
- [ ] Verify settings and workflow history remain under `%LOCALAPPDATA%\ULTRON AI`.

## Clean Windows 11 checklist

- [ ] Install Windows 11 on a separate PC or VM.
- [ ] Copy the portable folder or install from a compiled installer.
- [ ] Start the application without the development Python environment.
- [ ] Verify missing Ollama detection.
- [ ] Install Ollama and the configured model.
- [ ] Verify model detection.
- [ ] Verify microphone permissions.
- [ ] Verify voice mode.
- [ ] Verify browser automation and Chromium setup.
- [ ] Verify OCR.
- [ ] Test file operations in the dedicated test folder.
- [ ] Test application launch and window switching.
- [ ] Uninstall if an installer is available.
- [ ] Verify user settings and workflow history remain after uninstall.
- [ ] Reinstall and reopen the retained settings/workflow history.

## Voice acceptance checklist

- [ ] Start ULTRON.
- [ ] Enable Speak Mode.
- [ ] Speak: "What is the current date?"
- [ ] Verify microphone capture.
- [ ] Verify Faster-Whisper transcription.
- [ ] Verify a local Ollama response.
- [ ] Verify the response is spoken.
- [ ] Interrupt the spoken response.
- [ ] Speak: "Open Notepad."
- [ ] Verify Notepad opens.
- [ ] Speak text and verify it appears in Notepad.
- [ ] Ask ULTRON to save the file.
- [ ] Verify the saved file and reopen it.
- [ ] Test microphone permission denial.
- [ ] Test missing microphone.
- [ ] Test no-speech and recognition-failure retry behavior.
- [ ] Verify workers stop and no GUI freeze occurs.

## Installer checklist

- [ ] Compile `ULTRON.iss` with Inno Setup.
- [ ] Verify installation directory selection.
- [ ] Verify Start Menu shortcut.
- [ ] Verify desktop shortcut.
- [ ] Verify application launch after installation.
- [ ] Verify Ollama/model guidance.
- [ ] Verify uninstall.
- [ ] Verify `%LOCALAPPDATA%\ULTRON AI` remains after uninstall.
- [ ] Verify reinstall restores settings/workflow history.
- [ ] Verify signature status only if a valid certificate is used.
