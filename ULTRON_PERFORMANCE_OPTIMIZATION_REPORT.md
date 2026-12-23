# ULTRON Performance Optimization Report

## Summary

Phase 10 added privacy-safe timing instrumentation, incremental plain-chat output, a deterministic tool-selection path for unambiguous single-file creation, and lazy Whisper loading. The configured Ollama model remains `qwen2.5:7b-instruct-q4_K_M`; neither model was replaced nor downloaded.

The largest measured constraint is the 7B CPU model on this 8 GB PC: one short request reached 100% system CPU, about 4.2 GB combined Ollama-process RSS, and a 0.6 MB minimum available-memory reading. ULTRON cannot make this model fast on this hardware without a model/hardware change. The installed 3B model was much faster on one simple prompt, but this is not enough quality evidence to change the user's model.

## Changes implemented

- Added stage timings for Ollama calls, model load, planning, tool selection, each agent/tool iteration, workflow persistence, voice recording/transcription/speech, file creation and verification, Start Menu lookup, browser operations, setup checks, and UI construction.
- Metrics are JSONL in `memory\performance.jsonl` for source runs and `%LOCALAPPDATA%\ULTRON AI\performance.jsonl` for frozen runs. Only stage names, durations, model identifiers, token counts, and non-sensitive operational metadata are recorded. Prompt/user text, file paths, URLs, and search queries are filtered. Logging can be disabled with `ULTRON_DISABLE_PERFORMANCE_LOG=1`.
- Plain text chat now streams local Ollama output into the existing chat view. Tool-calling remains buffered so incomplete structured tool calls are never executed. Stream timing records time-to-first-token and total generation.
- For a clear, single-action named-file creation with no continuation context, tool selection now picks only `create_file` locally. Multi-action, contextual, or ambiguous requests still use the model selector.
- Whisper now loads only when Speak Mode is requested (or auto-start Speak Mode is configured), stays loaded for that voice session, and is released when returning to text mode. The configured Whisper size and CPU/int8 settings are unchanged.

## Before/after measurements

These are real observations, but they are not all controlled repeated trials. Hardware load and model-cache state varied; only comparable conclusions are claimed.

| Operation | Before | After | Interpretation |
|---|---:|---:|---|
| Capability selection for the same explicit named-file task | 17.439 s, 126 prompt tokens, 31 output tokens | 0.0029 s local routing; 0 model-selection calls | Measured selector stage dropped by about 99.98%; limited to the strict single-action case |
| Tool-agent decision for that task | 81.654 s, 1,490 prompt tokens, 16 tools supplied | 70.675 s, 684 prompt tokens, 1 tool supplied | Prompt tokens fell 54.1%; observed wall time fell 11.0 s (13.5%), but system/model-state differences mean this is indicative, not a guaranteed speedup |
| Serial planning + selection + tool-agent decision | 169.526 s | 118.276 s | Same task and model; observed 30.2% lower. Not attributable as a controlled improvement: the planner's reported model-load time differed (46.141 s before vs. 17.220 s after). The tool was not executed in either timing run. |
| Plain chat streamed response | Non-streamed warm arithmetic request: 11.633 s total; first-token time unavailable | 7.943 s to first token; 22.885 s total for a different short arithmetic prompt | Streaming exposed output earlier; prompts differ, so total latency is not an apples-to-apples comparison |
| Source window ready / text-mode process RSS | 0.996 s / 94.9 MB at ready; peak 651.2 MB while Whisper loaded in background | 1.956 s / 94.1 MB at ready; peak 93.9 MB during the text-mode sample, with no Whisper loader | Text mode no longer loads Whisper. Startup wall times include different import/system conditions and are not a claimed speed improvement. |
| Whisper first-use load after lazy loading | Previously loaded during every app startup | 5.598 s in one on-demand UI smoke test; model unloaded in 0.098 s | Model load is now paid only by users who enter Speak Mode; first-use delay is visible and explained in the UI |
| TXT write / read-back | 0.0169 s / 0.0002 s | 0.0134 s / 0.0005 s | Both verified; variation is too small/noisy to claim a change |
| DOCX write / read-back | 0.3449 s / 0.0359 s | 0.6738 s / 0.0630 s | Slower in the later run; no document-writer optimization was made |
| PDF write / read-back | 0.3077 s / 0.2572 s | 0.6630 s / 0.6160 s | Slower in the later run; no PDF optimization was made |
| Headless Chromium launch / example.com navigation | 2.766 s / 3.325 s | 3.836 s / 4.731 s | Later run was slower under different system conditions; browser behavior was not optimized |
| Notepad launch to visible window | Not measured before | 1.047 s | Newly measured; opened a blank window and closed only that new process |
| Existing portable executable startup / RSS | Not measured before Phase 10 | 5.261 s / 158.7 MB | Smoke-tested unchanged release binary in isolated app data; it does not contain Phase 10 source changes |

### Model and speech benchmarks

- Configured 7B model, short arithmetic request: first-after-unload 91.124 s (50.226 s load); warm 11.633 s. A later short cold-load sample took 40.169 s and reported 34.694 s load. The large spread confirms model load and system pressure dominate these results.
- Installed 3B model, same arithmetic prompt: first-after-unload 12.247 s (7.471 s load); warm 3.731 s. Both 3B and 7B answered the arithmetic question correctly. This is not a broad task-quality comparison; ULTRON's configured 7B default remains unchanged.
- Cached Whisper `base` and `small`, same 1.409-second generated English fixture: before-change transcription was 1.978 s and 4.692 s, respectively; after-change it was 3.273 s and 8.195 s under heavier system conditions. Both runs transcribed `Open Notepad.`. The sample is not a multilingual accuracy benchmark. `tiny` was not cached and was not downloaded.

### Resource findings

- PC: AMD Ryzen 5 7430U, 6 cores / 12 logical processors, 7.41 GiB reported RAM, AMD integrated graphics; Ollama reported no VRAM use.
- Dynamic process sampling during a 7B CPU request saw three Ollama/runner processes, combined RSS peak 4,201.7 MB, aggregate process CPU peak 623.5% (roughly 6.2 logical-core equivalents), system CPU peak 100%, and minimum available RAM 0.6 MB.
- The source UI's text-mode process peaked at 93.9 MB in the post-change smoke sample. Loading Whisper on demand peaked at 755.1 MB in a separate UI run. The two measurements were not concurrent with Ollama.
- A simultaneous Whisper + 7B stress run was deliberately not performed: the 7B-only sample already left virtually no available physical memory. Concurrent model contention remains a known 8 GB risk in Speak Mode.

## Validation

- Full regression suite: **49 tests passed** in 7.255 seconds (39 existing tests plus focused routing, streaming, telemetry, and voice-lifecycle coverage).
- Modified Python sources compiled successfully with `py_compile`.
- Real local 7B streamed chat returned `17 plus 25 is 42.`; measured first token at 7.943 seconds and total 22.885 seconds.
- Source UI opened in offscreen text mode without starting Whisper. A separate on-demand load/release smoke test confirmed the model was not resident after returning to text mode.
- DOCX/PDF/TXT output fixtures were created and read back in a temporary project test directory; no existing test files were overwritten.
- Browser smoke test navigated to `https://example.com` and verified HTTP 200 and the expected title.
- A newly launched blank Notepad window was measured and closed.
- The existing portable executable launched and closed successfully with isolated `LOCALAPPDATA`; it was not rebuilt.

## Remaining bottlenecks and limitations

- 7B CPU inference remains the dominant latency and memory bottleneck. A 0.6 MB minimum available-memory observation makes the current default unsuitable for consistently responsive 8 GB multitasking.
- An optional 3B setting may improve responsiveness, but the available correctness evidence is only one simple prompt. The application does not change models automatically.
- Whisper and Ollama were not stress-tested simultaneously. Speak Mode may still compete for CPU/RAM while the Ollama model is resident. Text mode avoids the Whisper allocation; leaving Speak Mode releases it.
- Cached small Whisper was slower than base on this English fixture, but changing the default could reduce Urdu/Roman-Urdu accuracy; no change was made.
- Real conversational voice, microphone-to-model-to-speech timing, interruption recovery, cancellation under load, and multilingual word-error rate remain unverified in this run.
- Browser and Office timings varied across runs; no optimization is claimed there.
- The existing portable binary predates these source changes. The user explicitly said not to rebuild; distribution of Phase 10 improvements requires a later approved packaging run.

## Recommendation

Keep the current 7B and Whisper defaults unchanged. The deterministic selector and on-demand Whisper behavior are low-risk improvements, but the 7B memory/CPU measurements show that a computer with 8 GB RAM may experience severe pressure. Offer the already available smaller model only as an explicit user choice after a representative quality evaluation. Do not describe the packaged release as containing these source optimizations until it is rebuilt and retested.
